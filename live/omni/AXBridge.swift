// Local, read-only accessibility queries. GUI input always goes via Live.
import AppKit
import ApplicationServices

func axAttr(_ node: AXUIElement, _ name: String) -> CFTypeRef? {
    var v: CFTypeRef?
    guard AXUIElementCopyAttributeValue(node, name as CFString, &v) == .success else { return nil }
    return v
}

func axNode(_ value: CFTypeRef?) -> AXUIElement? {
    guard let value, CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
    return (value as! AXUIElement)
}

func axRect(_ node: AXUIElement) -> CGRect? {
    guard let p = axAttr(node, "AXPosition"), let s = axAttr(node, "AXSize"),
          CFGetTypeID(p) == AXValueGetTypeID(), CFGetTypeID(s) == AXValueGetTypeID() else { return nil }
    var point = CGPoint.zero, size = CGSize.zero
    guard AXValueGetValue(p as! AXValue, .cgPoint, &point),
          AXValueGetValue(s as! AXValue, .cgSize, &size) else { return nil }
    return CGRect(origin: point, size: size)
}

func axHit(_ point: CGPoint) -> AXUIElement? {
    var el: AXUIElement?
    let system = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(system, 0.18)
    guard AXUIElementCopyElementAtPosition(system, Float(point.x), Float(point.y), &el) == .success
    else { return nil }
    return el
}

private func front() -> (AXUIElement, String)? {
    // Establish a WindowServer connection on a non-AppKit worker before
    // the first system-wide AX query (which may precede any Dock lookup).
    if let active = NSWorkspace.shared.frontmostApplication, active.activationPolicy == .regular,
       let id = active.bundleIdentifier?.lowercased() {
        let node = AXUIElementCreateApplication(active.processIdentifier)
        AXUIElementSetMessagingTimeout(node, 0.18)
        if axAttr(node, "AXFrontmost") as? Bool == true { return (node, id) }
    }
    let sys = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(sys, 0.18)
    var pid: pid_t = 0
    guard let app = axNode(axAttr(sys, "AXFocusedApplication")),
          AXUIElementGetPid(app, &pid) == .success, pid > 1,
          let process = NSRunningApplication(processIdentifier: pid),
          process.activationPolicy == .regular, let id = process.bundleIdentifier?.lowercased()
    else { return nil }
    AXUIElementSetMessagingTimeout(app, 0.18)
    return (app, id)
}

private typealias Record = [String: Any]
private func point(_ node: AXUIElement, _ box: CGRect, _ app: String) -> Record {
    let screen = CGDisplayBounds(CGMainDisplayID())
    guard screen.contains(box), box.width >= 4, box.height >= 4 else { return ["status": "outside_display"] }
    return ["status": "ok", "bundle": app, "role": axAttr(node, "AXRole") as? String ?? "",
            "box": [box.midX-screen.minX, box.midY-screen.minY, box.width, box.height],
            "display": [screen.width, screen.height]]
}

private func dock(_ target: String, _ scope: String) -> Record {
    let missing: Record = ["status": "missing"]
    guard let process = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.dock").first else { return missing }
    let app = AXUIElementCreateApplication(process.processIdentifier)
    AXUIElementSetMessagingTimeout(app, 0.18)
    guard let children = axAttr(app, "AXChildren") as? [AXUIElement] else { return missing }
    let wanted = target.lowercased()
    guard !wanted.isEmpty else { return missing }
    let items = children.flatMap { axAttr($0, "AXChildren") as? [AXUIElement] ?? [] }
    let matches = items.filter { item in
        guard axAttr(item, "AXSubrole") as? String == "AXApplicationDockItem",
              let name = (axAttr(item, "AXTitle") as? String)?.lowercased() else { return false }
        return name == wanted || (wanted.count >= 3 && name.hasSuffix(" " + wanted))
    }
    guard matches.count == 1, let item = matches.first else {
        return matches.isEmpty ? missing : ["status": "ambiguous"]
    }
    guard let url = axAttr(item, "AXURL") as? URL, url.isFileURL, url.pathExtension == "app",
          let id = Bundle(url: url)?.bundleIdentifier?.lowercased(),
          scope.isEmpty || id == scope else { return ["status": "outside_scope"] }
    if front()?.1 == id { return ["status": "already_front"] }
    guard let rect = axRect(item), let hit = axHit(CGPoint(x: rect.midX, y: rect.midY)),
          CFEqual(hit, item), axRect(item) == rect else { return ["status": "obscured"] }
    return point(item, rect, id)
}

// Optional test scope, parallel to the client's --protect-open. The caller
// serializes queries. Compare identities, never titles or file paths.
private var originalWindows: [AXUIElement] = []

// Only the session sees the opaque identity. A lookup may be rejected before
// the client clicks it, so it must not displace the last confirmed target.
private struct EditorBinding {
    let token = UUID().uuidString
    let window: AXUIElement
    let node: AXUIElement
    let editor: AXUIElement?
    func matches(_ focus: AXUIElement) -> Bool {
        if CFEqual(focus, node) || editor.map({ CFEqual(focus, $0) }) == true { return true }
        // Composite controls can create a fresh inner editor on activation.
        guard let parent = axNode(axAttr(focus, "AXParent")), CFEqual(parent, node),
              let children = axAttr(node, "AXChildren") as? [AXUIElement],
              children.count <= 32 else { return false }
        var unique: AXUIElement?
        for child in children {
            guard let role = axAttr(child, "AXRole") as? String else { return false }
            if axEditorRoles.contains(role) {
                guard unique == nil else { return false }
                unique = child
            }
        }
        return unique.map { CFEqual($0, focus) } == true
    }
}
private var boundEditor: EditorBinding?
private var candidateEditor: EditorBinding?

// A protected window cannot receive input. For an already selected, unique
// menu item, only admit an explicit new-document command. No coordinates,
// action sequence, shortcut or menu labels are supplied to the model here.
func safeOutsideDocument(_ node: AXUIElement) -> Bool {
    let role = axAttr(node, "AXRole") as? String
    if role == "AXMenuBarItem" { return true }
    guard role == "AXMenuItem", let title = axAttr(node, "AXTitle") as? String else { return false }
    let label = title.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
    let creation = ["new", "new file", "new document", "new presentation",
                    "new workbook", "new spreadsheet", "new drawing", "new project",
                    "新建", "新建文件", "新建文档", "新建演示文稿", "新建工作簿"]
    return creation.contains(label)
}

private func inspect(_ op: String, _ target: String, _ scope: String) -> Record {
    guard AXIsProcessTrusted() else { return ["status": "unavailable"] }
    if op == "check" { return ["status": "ok"] }
    if op == "protect" {
        guard !scope.isEmpty else { return ["status": "outside_scope"] }
        var before = [AXUIElement]()
        for app in NSWorkspace.shared.runningApplications where app.bundleIdentifier?.lowercased() == scope {
            let root = AXUIElementCreateApplication(app.processIdentifier)
            AXUIElementSetMessagingTimeout(root, 0.25)
            guard let all = axAttr(root, "AXWindows") as? [AXUIElement] else { return ["status": "unverified"] }
            before.append(contentsOf: all)
        }
        originalWindows = before
        return ["status": "ok", "count": before.count]
    }
    if op == "dock" { return dock(target, scope) }
    guard let (app, id) = front(), scope.isEmpty || id == scope else { return ["status": "outside_scope"] }
    let excluded = ["com.apple.systempreferences", "com.apple.systemsettings", "com.apple.securityagent",
                    "com.apple.keychainaccess", "com.apple.passwords", "com.apple.terminal",
                    "com.apple.loginwindow", "com.apple.scripteditor2", "com.googlecode.iterm2"]
    guard !excluded.contains(id), !id.hasPrefix("com.apple.security.") else { return ["status": "outside_scope"] }
    let window = axNode(axAttr(app, "AXFocusedWindow"))
    let old = window.map { w in originalWindows.contains(where: { CFEqual($0, w) }) } ?? !originalWindows.isEmpty
    if op == "control" {
        do {
            guard let (node, rect) = try visibleAXControl(app, target, menusOnly: old) else {
                if let (node, rect) = try menuEntrance(app, target: target, protected: old) {
                    guard front()?.1 == id else { return ["status": "outside_scope"] }
                    var response = point(node, rect, id)
                    response["parent"] = true
                    return response
                }
                return ["status": old ? "protected" : "missing"]
            }
            if old && !safeOutsideDocument(node) { return ["status": "protected"] }
            guard front()?.1 == id else { return ["status": "outside_scope"] }
            var response = point(node, rect, id)
            if let role = response["role"] as? String, role == "AXLayoutItem" || axEditorRoles.contains(role) {
                guard let window, let current = axNode(axAttr(app, "AXFocusedWindow")),
                      CFEqual(window, current) else { return ["status": "unverified"] }
                let child = role == "AXLayoutItem" ?
                    (axAttr(node, "AXChildren") as? [AXUIElement])?.first(where: {
                        axAttr($0, "AXRole") as? String == "AXTextArea"
                    }) : nil
                let binding = EditorBinding(window: window, node: node, editor: child)
                candidateEditor = binding
                response["binding"] = binding.token
            }
            return response
        } catch { return ["status": "unverified"] }
    }
    // Never return the document title, field value, URL, or contents.
    let focused = axNode(axAttr(app, "AXFocusedUIElement"))
    var result: Record = ["status": "ok", "bundle": id, "window": window != nil, "protected": old,
                          "focus": focused.flatMap { axAttr($0, "AXRole") as? String } ?? "",
                          "secure": focused.flatMap { axAttr($0, "AXSubrole") as? String } == "AXSecureTextField"]
    if op == "state", let candidate = candidateEditor, candidate.token == target {
        boundEditor = candidate
        candidateEditor = nil
    }
    if op == "state", let binding = boundEditor, binding.token == target {
        result["binding"] = binding.token
        result["sameWindow"] = window.map { CFEqual(binding.window, $0) } ?? false
        result["sameEditor"] = focused.map { binding.matches($0) } ?? false
    }
    if let edit = focused, let rect = axRect(edit) {
        result["focusBox"] = [rect.midX, rect.midY, rect.width, rect.height]
        result["display"] = [CGDisplayBounds(CGMainDisplayID()).width, CGDisplayBounds(CGMainDisplayID()).height]
    }
    if op == "names" {
        result["names"] = visibleAXNames(app, menusOnly: old)
        if old { result["permitted"] = protectedCommands(app) }
    }
    return result
}

@_cdecl("live_ax_inspect")
public func liveAXInspect(_ operation: UnsafePointer<CChar>, _ name: UnsafePointer<CChar>,
                         _ bundle: UnsafePointer<CChar>, _ buffer: UnsafeMutablePointer<UInt8>,
                         _ capacity: Int32) -> Int32 {
    autoreleasepool {
        guard let op = String(validatingUTF8: operation), let target = String(validatingUTF8: name),
              let scope = String(validatingUTF8: bundle), target.count <= 96,
              let data = try? JSONSerialization.data(withJSONObject: inspect(op, target, scope.lowercased())),
              data.count <= capacity else { return -1 }
        data.copyBytes(to: buffer, count: data.count)
        return Int32(data.count)
    }
}
