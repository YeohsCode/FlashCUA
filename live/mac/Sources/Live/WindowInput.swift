import Foundation
import CoreGraphics

/// A correction can restart decoding on the same captured frame. Invalidate
/// the action already in flight, not the frame the corrected turn can reuse.
/// Accessed under Session's lock from the video, receive and input queues.
struct WindowFrames {
    private var frames: [UInt32: Int] = [:]
    private var latest: UInt32 = 0, cancelled: UInt32 = 0
    private var stopped = false

    mutating func sent(_ frame: UInt32, version: Int) {
        frames[frame] = version
        frames[frame &- 600] = nil
    }
    mutating func observe(_ action: UInt32, frame: UInt32) -> Int? {
        latest = max(latest, action)
        return version(action, frame: frame)
    }
    func version(_ action: UInt32, frame: UInt32) -> Int? {
        current(action) ? frames[frame] : nil
    }
    func current(_ action: UInt32) -> Bool { !stopped && action > cancelled }
    mutating func interrupt(stop: Bool = false) {
        cancelled = latest
        stopped = stop
        if stop { frames.removeAll() }
    }
}

/// Enforce the same pointer-only policy on a bound window and the local desktop.
enum WindowInput {
    static func problem(_ step: Step, units: (Double, Double)) -> String? {
        // Enforce pointer navigation at the delivery boundary too. The
        // server grammar is a convenience, not the client's trust boundary.
        if case .text(let text) = step {
            guard !text.unicodeScalars.contains(where: {
                ($0.value < 32 && $0.value != 10) || $0.value == 127
            }) else { return "Use printable text and paragraph breaks only" }
            return nil
        }
        guard case .event(let name, let args, let held) = step else { return nil }
        guard held.isEmpty else { return "Use the pointer without modifiers" }
        switch name {
        case "key", "keydown", "keyup", "mousedown", "mouseup", "type":
            return "Use pointer navigation and literal text only"
        case "click", "right", "middle", "double", "triple", "move", "drag", "scroll":
            let coords = name == "scroll" ? args.dropFirst() : args[...]
            if coords.isEmpty && name != "scroll" {
                return "Give the target position in the captured image"
            }
            for (i, v) in coords.enumerated() {
                guard let n = Double(v), n.isFinite, n >= 0, n <= (i % 2 == 0 ? units.0 : units.1)
                else { return "Target outside the captured image" }
            }
        default: break
        }
        return nil
    }
}
