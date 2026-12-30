import Foundation

/// The local launcher publishes one private file after model warm-up.
/// Pin its contents across reconnects. Never fall back to ~/live or a relay.
struct LocalEndpoint: Decodable {
    let relay: String
    let key: String
    let asr: String
    var voice: Bool? = nil
    var execute: Bool? = nil
    var marks: Bool? = nil
    var gallery: Bool? = nil
    var pixelCoordinates: Bool? = nil
    private enum CodingKeys: String, CodingKey {
        case relay, key, asr, voice, execute, marks, gallery
        case pixelCoordinates = "pixel_coordinates"
    }
    var omni: Bool { asr == "omni-v1" }
    var hasMicrophone: Bool { asr == "1" || (omni && voice == true) }
    private var compatible: Bool {
        if omni { return voice != nil && execute != nil && (gallery != true || marks == true) }
        return ["0", "1"].contains(asr) && voice == nil && execute == nil && marks == nil &&
            gallery == nil && pixelCoordinates == nil
    }

    /// Use the same frame for the handshake and the inclusive local input limits.
    func omniHandshake(width: Int, height: Int) -> (units: (Double, Double), control: [String: Any]) {
        let pixels = pixelCoordinates == true
        var control: [String: Any] = ["omni": pixels ? 2 : 1, "execute": execute == true, "voice": voice == true]
        if pixels { control["frame_size"] = [width, height] }
        let units = pixels ? (Double(width - 1), Double(height - 1)) : (999.0, 999.0)
        return (units, control)
    }

    /// A missing or mistyped --window must never silently enable the desktop.
    /// Only the interactive panel is available through a local endpoint.
    static func validLaunch(mode: String, arguments: [String]) -> Bool {
        guard mode == "app" else { return false }
        var seen = Set<String>(), iterator = arguments.makeIterator()
        while let flag = iterator.next() {
            guard seen.insert(flag).inserted else { return false }
            switch flag {
            case "--desktop", "--require-access", "--typed-only", "--protect-open": continue
            case "--window", "--endpoint", "--size", "--tick", "--engine", "--allow-apps":
                guard let value = iterator.next(), !value.isEmpty, !value.hasPrefix("--") else { return false }
                if flag == "--allow-apps" {
                    let ids = value.split(separator: ",", omittingEmptySubsequences: false)
                    guard ids.allSatisfy({ id in
                        id.contains(".") && id.allSatisfy { $0.isLetter || $0.isNumber || ".-".contains($0) }
                    }) else { return false }
                }
                if flag == "--tick", !(Double(value).map { (1...60000).contains($0) } ?? false) { return false }
            default: return false
            }
        }
        return seen.contains("--endpoint") && (seen.contains("--desktop") != seen.contains("--window")) &&
            (!seen.contains("--allow-apps") || seen.contains("--desktop")) &&
            (!seen.contains("--protect-open") || seen.contains("--allow-apps"))
    }

    static func read(_ path: String) -> LocalEndpoint? {
        guard path.hasPrefix("/"), !path.utf8.contains(0) else { return nil }
        let descriptor = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK)
        guard descriptor >= 0 else { return nil }
        let handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
        var info = stat()
        guard fstat(descriptor, &info) == 0, info.st_uid == geteuid(),
              (info.st_mode & S_IFMT) == S_IFREG, info.st_mode & 0o077 == 0,
              let data = try? handle.read(upToCount: 4097), data.count <= 4096,
              let endpoint = try? JSONDecoder().decode(Self.self, from: data),
              endpoint.compatible, !endpoint.key.isEmpty, !endpoint.key.utf8.contains(0),
              endpoint.relay.hasPrefix("127.0.0.1:"),
              let port = UInt16(endpoint.relay.dropFirst("127.0.0.1:".count)),
              port > 0, endpoint.relay == "127.0.0.1:\(port)" else { return nil }
        return endpoint
    }
}
