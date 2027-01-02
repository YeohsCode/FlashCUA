import AppKit
import ApplicationServices
import Foundation

/// 只读采集当前前景非受保护窗口的可见交互控件及模型像素坐标，
/// 仅在 Executor 重复卡住时辅助 Planner 精确点击按钮/横幅/输入框。
/// 绝不读取受保护应用（AI IDE / 终端 / 系统设置 / 钥匙串）及输入框的敏感文本值。
enum AXHint {
    private static let allowedRoles: Set<String> = [
        kAXButtonRole as String,
        kAXRadioButtonRole as String,
        kAXCheckBoxRole as String,
        kAXMenuButtonRole as String,
        kAXPopUpButtonRole as String,
        "AXTab",
        "AXLink",
        kAXTextFieldRole as String,
        "AXSearchField",
        kAXComboBoxRole as String,
    ]
    private static let textInputRoles: Set<String> = [
        kAXTextFieldRole as String,
        "AXSearchField",
        kAXComboBoxRole as String,
    ]

    struct Item: Codable {
        let role: String
        let label: String
        let x: Int
        let y: Int
        let sheet: Bool
    }

    static func dumpJSON(units: (Double, Double), blockedPrefixes: [String], maxItems: Int = 25, targetBundle: String? = nil) -> String {
        guard AXIsProcessTrusted() else { return "[]" }
        let app: NSRunningApplication?
        if let raw = targetBundle?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(), !raw.isEmpty {
            guard !blockedPrefixes.contains(where: { raw.hasPrefix($0) }) else { return "[]" }
            app = NSWorkspace.shared.runningApplications.first {
                ($0.bundleIdentifier?.lowercased() ?? "") == raw && !$0.isTerminated
            }
        } else {
            app = NSWorkspace.shared.frontmostApplication
        }
        guard let app,
              let bundle = app.bundleIdentifier?.lowercased(),
              !bundle.isEmpty,
              !blockedPrefixes.contains(where: { bundle.hasPrefix($0) }) else {
            return "[]"
        }
        let area = CGDisplayBounds(CGMainDisplayID())
        guard area.width > 1, area.height > 1 else { return "[]" }

        let root = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(root, 0.2)

        var roots: [(AXUIElement, Bool)] = []
        if let focused = copyElement(root, kAXFocusedWindowAttribute as CFString) {
            roots.append((focused, false))
        } else if let main = copyElement(root, kAXMainWindowAttribute as CFString) {
            roots.append((main, false))
        }
        guard !roots.isEmpty else { return "[]" }

        // 先将弹窗/Sheet 放在队列前面，提高卡在弹窗按钮上的命中优先级。
        var queue: [(AXUIElement, Int, Bool)] = []
        for (win, _) in roots {
            if let sheets = copyElements(win, "AXSheets" as CFString) {
                for s in sheets { queue.append((s, 0, true)) }
            }
            queue.append((win, 0, false))
        }

        var items: [Item] = []
        var seen = Set<String>()
        var head = 0
        var visited = 0
        let maxVisited = 400
        let maxDepth = 10

        while head < queue.count, visited < maxVisited, items.count < maxItems * 3 {
            let (el, depth, inSheet) = queue[head]
            head += 1
            visited += 1

            let role = copyString(el, kAXRoleAttribute as CFString) ?? ""
            let isSheet = inSheet || role == "AXSheet"

            if allowedRoles.contains(role),
               let rect = copyFrame(el),
               rect.width >= 6, rect.height >= 6,
               area.intersects(rect) {
                let label = extractLabel(el, role: role)
                if !label.isEmpty || textInputRoles.contains(role) {
                    let cx = rect.midX
                    let cy = rect.midY
                    if area.contains(CGPoint(x: cx, y: cy)) {
                        let mx = Int(((cx - area.minX) / (area.width - 1) * units.0).rounded())
                        let my = Int(((cy - area.minY) / (area.height - 1) * units.1).rounded())
                        let shortRole = role.hasPrefix("AX") ? String(role.dropFirst(2)).lowercased() : role.lowercased()
                        let key = "\(shortRole)|\(label)|\(mx / 4)|\(my / 4)"
                        if seen.insert(key).inserted {
                            items.append(Item(role: shortRole, label: label, x: mx, y: my, sheet: isSheet))
                        }
                    }
                }
            }

            guard depth < maxDepth else { continue }
            if let sheets = copyElements(el, "AXSheets" as CFString) {
                for s in sheets { queue.append((s, depth + 1, true)) }
            }
            if let children = copyElements(el, kAXChildrenAttribute as CFString) {
                for c in children.prefix(60) {
                    queue.append((c, depth + 1, isSheet))
                }
            }
        }

        // 弹窗控件优先，其次保留扫描顺序（自上而下/由外向内），仅输出前 maxItems 项。
        let ordered = items.sorted { lhs, rhs in
            if lhs.sheet != rhs.sheet { return lhs.sheet && !rhs.sheet }
            return false
        }.prefix(maxItems)

        let payload = ordered.map { item -> [String: Any] in
            var dict: [String: Any] = ["role": item.role, "label": item.label, "x": item.x, "y": item.y]
            if item.sheet { dict["sheet"] = true }
            return dict
        }
        guard let data = try? JSONSerialization.data(withJSONObject: payload),
              let json = String(data: data, encoding: .utf8) else { return "[]" }
        return json
    }

    private static func extractLabel(_ el: AXUIElement, role: String) -> String {
        let keys: [CFString]
        if textInputRoles.contains(role) {
            // 输入框仅读占位符/标题/无障碍描述，避免泄露已输入的敏感内容。
            keys = [kAXTitleAttribute as CFString, kAXDescriptionAttribute as CFString, "AXPlaceholderValue" as CFString]
        } else {
            keys = [kAXTitleAttribute as CFString, kAXDescriptionAttribute as CFString, kAXValueAttribute as CFString]
        }
        for key in keys {
            if let s = copyString(el, key)?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty {
                return s.count > 40 ? String(s.prefix(40)) : s
            }
        }
        return ""
    }

    private static func copyString(_ el: AXUIElement, _ attr: CFString) -> String? {
        var ref: CFTypeRef?
        guard AXUIElementCopyAttributeValue(el, attr, &ref) == .success,
              let s = ref as? String else { return nil }
        return s
    }

    private static func copyElement(_ el: AXUIElement, _ attr: CFString) -> AXUIElement? {
        var ref: CFTypeRef?
        guard AXUIElementCopyAttributeValue(el, attr, &ref) == .success,
              let ref, CFGetTypeID(ref) == AXUIElementGetTypeID() else { return nil }
        return (ref as! AXUIElement)
    }

    private static func copyElements(_ el: AXUIElement, _ attr: CFString) -> [AXUIElement]? {
        var ref: CFTypeRef?
        guard AXUIElementCopyAttributeValue(el, attr, &ref) == .success,
              let list = ref as? [AXUIElement] else { return nil }
        return list
    }

    private static func copyFrame(_ el: AXUIElement) -> CGRect? {
        var posRef: CFTypeRef?
        var sizeRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(el, kAXPositionAttribute as CFString, &posRef) == .success,
              AXUIElementCopyAttributeValue(el, kAXSizeAttribute as CFString, &sizeRef) == .success,
              let posRef, let sizeRef,
              CFGetTypeID(posRef) == AXValueGetTypeID(),
              CFGetTypeID(sizeRef) == AXValueGetTypeID() else { return nil }
        var p = CGPoint.zero
        var s = CGSize.zero
        guard AXValueGetValue(posRef as! AXValue, .cgPoint, &p),
              AXValueGetValue(sizeRef as! AXValue, .cgSize, &s) else { return nil }
        return CGRect(origin: p, size: s)
    }
}
