import AppKit
import ApplicationServices

// Read controls only. Do not read text values,
// web content, rows, tables, file browsers or arbitrary application windows.
private let axContainers: Set<String> = [
    "AXWindow", "AXSheet", "AXDrawer", "AXPopover", "AXGroup", "AXSplitGroup",
    "AXToolbar", "AXTabGroup", "AXRadioGroup", "AXMenuBar", "AXMenu", "AXScrollArea", "AXLayoutArea"
]
let axEditorRoles: Set<String> = ["AXTextField", "AXTextArea", "AXComboBox", "AXTextView"]
private let axControls = Set([
    "AXMenuBarItem", "AXMenuItem", "AXButton", "AXCheckBox", "AXRadioButton",
    "AXPopUpButton", "AXMenuButton", "AXDisclosureTriangle", "AXTab", "AXLayoutItem"
]).union(axEditorRoles)

private func axLiteral(_ s: String) -> String {
    s.precomposedStringWithCanonicalMapping.trimmingCharacters(in: .whitespacesAndNewlines)
}

private func axCenterHits(_ node: AXUIElement, _ box: CGRect) -> Bool {
    guard box.width >= 4, box.height >= 4, box.width.isFinite, box.height.isFinite,
          box.midX.isFinite, box.midY.isFinite,
          let hit = axHit(CGPoint(x: box.midX, y: box.midY)) else { return false }
    if CFEqual(hit, node) { return true }
    if axAttr(node, "AXRole") as? String == "AXLayoutItem",
       axAttr(hit, "AXRole") as? String != "AXTextArea" { return false }
    guard let parent = axNode(axAttr(hit, "AXParent")) else { return false }
    return CFEqual(parent, node)
}

// False means traversal was incomplete. A partial traversal may provide
// hints, but cannot establish uniqueness for a click.
private func walkAXControls(_ app: AXUIElement, hints: Bool, menusOnly: Bool,
                            visit: (AXUIElement, String) -> Bool) -> Bool {
    let end = ProcessInfo.processInfo.systemUptime + (hints ? 0.18 : 0.45)
    let roots = menusOnly ? ["AXMenuBar"] : ["AXMenuBar", "AXFocusedWindow"]
    var queue = roots.compactMap { axNode(axAttr(app, $0)) }
    let limit = 512
    var cursor = 0
    while cursor < queue.count {
        guard ProcessInfo.processInfo.systemUptime < end else { return false }
        let item = queue[cursor]
        cursor += 1
        guard let role = axAttr(item, "AXRole") as? String else { continue }
        if axControls.contains(role) {
            if role == "AXLayoutItem" {
                // A canvas may label the container and leave the actual text
                // area unnamed and inactive until clicked. The parent must
                // be enabled. Keyboard focus is checked separately on input.
                guard let children = axAttr(item, "AXChildren") as? [AXUIElement],
                      children.count <= 32, queue.count + children.count <= limit else { return false }
                var editors: [AXUIElement] = []
                for child in children {
                    guard let childRole = axAttr(child, "AXRole") as? String else { return false }
                    if childRole == "AXButton" || childRole == "AXMenuButton" { queue.append(child) }
                    if axEditorRoles.contains(childRole) { editors.append(child) }
                }
                guard editors.count == 1, axAttr(editors[0], "AXRole") as? String == "AXTextArea",
                      axAttr(editors[0], "AXSubrole") as? String != "AXSecureTextField",
                      axAttr(item, "AXEnabled") as? Bool == true else { continue }
            }
            if axAttr(item, "AXSubrole") as? String == "AXSecureTextField" { continue }
            if !visit(item, role) { return false }
            if role != "AXMenuBarItem" && (hints || role != "AXMenuItem") { continue }
        } else if !axContainers.contains(role) { continue }
        if role == "AXMenu" {
            guard let box = axRect(item), box.width > 0, box.height > 0,
                  let hit = axHit(CGPoint(x: box.midX, y: box.midY)),
                  CFEqual(hit, item) || axNode(axAttr(hit, "AXParent")).map({ CFEqual($0, item) }) == true
            else { continue }
        }
        // Asking for index zero on an empty AXChildren list can be an error.
        let key = kAXChildrenAttribute as CFString
        var count = 0
        let status = AXUIElementGetAttributeValueCount(item, key, &count)
        if status == .noValue || status == .attributeUnsupported { continue }
        guard status == .success, (0...limit - queue.count).contains(count) else { return false }
        if count == 0 { continue }
        var result: CFArray?
        guard AXUIElementCopyAttributeValues(item, key, 0, count, &result) == .success,
              let children = result as? [AXUIElement], children.count == count else { return false }
        // The first menu belongs to the OS. Exclude its entire subtree.
        queue.append(contentsOf: children.dropFirst(role == "AXMenuBar" ? 1 : 0))
    }
    return ProcessInfo.processInfo.systemUptime < end
}

private enum MatchError: Error { case incomplete }

func visibleAXControl(_ app: AXUIElement, _ target: String, menusOnly: Bool = false) throws -> (AXUIElement, CGRect)? {
    let wanted = axLiteral(target)
    guard !wanted.isEmpty, wanted.count <= 96 else { return nil }
    var match: AXUIElement?
    var blocked = false
    let complete = walkAXControls(app, hints: false, menusOnly: menusOnly) { item, _ in
        guard ["AXTitle", "AXDescription", "AXHelp", "AXPlaceholderValue"].contains(where: {
            (axAttr(item, $0) as? String).map(axLiteral) == wanted
        }) else { return true }
        guard axAttr(item, "AXEnabled") as? Bool != false,
              let box = axRect(item), axCenterHits(item, box) else { blocked = true; return true }
        if let previous = match, !CFEqual(previous, item) { return false }
        match = item
        return true
    }
    guard complete else { throw MatchError.incomplete }
    guard let node = match else {
        if blocked { throw MatchError.incomplete }
        return nil
    }
    guard axAttr(node, "AXEnabled") as? Bool != false,
          let box = axRect(node), axCenterHits(node, box) else { throw MatchError.incomplete }
    return (node, box)
}

func visibleAXNames(_ app: AXUIElement, menusOnly: Bool = false) -> [String] {
    var names: [String] = []
    var menu: [String] = []
    var fields: [String] = []
    _ = walkAXControls(app, hints: true, menusOnly: menusOnly) { item, role in
        // Avoid recent-file and other user content in menu hints. A verified,
        // safe creation command may be exposed only while actually visible.
        if role == "AXMenuItem" {
            if axAttr(item, "AXEnabled") as? Bool == true, let box = axRect(item), axCenterHits(item, box),
               safeOutsideDocument(item), let name = axAttr(item, "AXTitle") as? String { menu.append(name) }
            return true
        }
        let field = role == "AXLayoutItem" || axEditorRoles.contains(role)
        guard field || (names.count < 16 && ["AXMenuBarItem", "AXButton", "AXMenuButton", "AXCheckBox"].contains(role)),
              axAttr(item, "AXEnabled") as? Bool != false,
              let box = axRect(item), axCenterHits(item, box) else { return true }
        for key in ["AXTitle", "AXDescription", "AXPlaceholderValue"] {
            guard let text = axAttr(item, key) as? String else { continue }
            let label = axLiteral(text)
            guard (1...28).contains(label.count), !names.contains(label),
                  label.rangeOfCharacter(from: .controlCharacters) == nil,
                  label.rangeOfCharacter(from: CharacterSet(charactersIn: "/\\.:")) == nil else { continue }
            if field { fields.append(label) } else { names.append(label) }
            break
        }
        return fields.count < 8
    }
    return menu.isEmpty ? fields + names : menu
}

// A hidden command has a zero-sized frame. Return its visible parent only.
// No menu contents are returned to the inference engine from this lookup.
func menuEntrance(_ app: AXUIElement, target: String, protected: Bool) throws -> (AXUIElement, CGRect)? {
    let until = ProcessInfo.processInfo.systemUptime + 0.35
    guard let bar = axNode(axAttr(app, "AXMenuBar")),
          let titles = axAttr(bar, "AXChildren") as? [AXUIElement] else { return nil }
    var count = 0
    var found: AXUIElement?
    for title in titles.dropFirst() {
        guard let menus = axAttr(title, "AXChildren") as? [AXUIElement] else { continue }
        for menu in menus {
            guard let items = axAttr(menu, "AXChildren") as? [AXUIElement] else { continue }
            count += items.count
            guard count <= 640 else { throw MatchError.incomplete }
            for item in items {
                guard ProcessInfo.processInfo.systemUptime < until else { throw MatchError.incomplete }
                guard axAttr(item, "AXTitle") as? String == target else { continue }
                guard found == nil, axAttr(item, "AXRole") as? String == "AXMenuItem",
                      axAttr(item, "AXEnabled") as? Bool == true,
                      !protected || safeOutsideDocument(item), axRect(item)?.isEmpty == true,
                      axRect(menu)?.isEmpty == true else { throw MatchError.incomplete }
                found = title
            }
        }
    }
    guard let parent = found, axAttr(parent, "AXEnabled") as? Bool == true,
          let box = axRect(parent), axCenterHits(parent, box) else { return nil }
    return (parent, box)
}

// Return only the names of commands a protected session could actually
// request. Do not expose file lists or use hidden geometry for clicking.
func protectedCommands(_ app: AXUIElement) -> [String] {
    guard let bar = axNode(axAttr(app, "AXMenuBar")),
          let titles = axAttr(bar, "AXChildren") as? [AXUIElement] else { return [] }
    let until = ProcessInfo.processInfo.systemUptime + 0.32
    var choices: [String] = []
    for title in titles.dropFirst() {
        guard let menus = axAttr(title, "AXChildren") as? [AXUIElement] else { continue }
        for menu in menus {
            guard let items = axAttr(menu, "AXChildren") as? [AXUIElement] else { continue }
            for item in items {
                guard ProcessInfo.processInfo.systemUptime < until else { return [] }
                if safeOutsideDocument(item), axAttr(item, "AXEnabled") as? Bool == true,
                   let label = axAttr(item, "AXTitle") as? String { choices.append(label) }
            }
        }
    }
    return choices.filter { candidate in choices.filter { $0 == candidate }.count == 1 }
}
