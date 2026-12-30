import Foundation

/// Server-side validation is repeated at the boundary to the real input device.
enum DuplexCommand {
    static func valid(_ program: String, steps: [Step], units: (Double, Double)) -> Bool {
        guard steps.count == 1, program.hasPrefix("«"), program.hasSuffix("»") else { return false }
        switch steps[0] {
        case .text(let text):
            return !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                text.utf8.count <= 8192 && program.hasPrefix("«type!\"") && program.hasSuffix("\"»")
        case .event(let name, let args, let held):
            guard held.isEmpty else { return false }
            let count: Int
            switch name {
            case "click", "right", "double", "move": count = 2
            case "drag": count = 4
            case "scroll": count = 3
            default: return false
            }
            guard args.count == count,
                  program == "«\(name)!\(args.joined(separator: ","))»" else { return false }
            for (i, word) in args.enumerated() {
                guard let n = Int(word), String(n) == word else { return false }
                if name == "scroll" && i == 0 {
                    if n == 0 || !(-20...20).contains(n) { return false }
                }
            }
            // Share the per-axis bounds check, including both drag points and the scroll target.
            return WindowInput.problem(steps[0], units: units) == nil
        case .bad: return false
        }
    }
}
